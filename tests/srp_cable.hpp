// Exercise production route invalidation and native SRP/mDNS. The platform
// worker and its explicit discovery opt-in are modeled at 100 ms intervals.
#pragma once

static void CableDiscovery(Core &sim, Node &first, Node &second, Node &peer, Node &lan,
                           const Ip6::SockAddr &old, const Ip6::SockAddr &replacement,
                           Srp::Client::Service &service, bool renumber)
{
    auto *a = &first.GetInstance(), *b = &second.GetInstance();
    auto &client = peer.Get<Srp::Client>();
    Ip6::Prefix link, omr, original, winner;
    otRoutePreference preference;
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(b, &link));
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(b, &original, &preference));
    SuccessOrQuit(winner.FromString(renumber ? "fd31:42:2::/64" : "fd31:42:1::/64"));
    const auto *source = lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(source && address.MatchesPrefix(original) && resolvedAddress == address);
    discovered_b.init(source->mFields.m8, address.mFields.m8, WiredTrial::Now());
    discovered_b.off();
    unsigned epoch = discovered_b.discovery_epoch();
    auto stop = [](otInstance *ot) {
        SuccessOrQuit(otMdnsSetEnabled(ot, false, 1));
        otSrpServerSetEnabled(ot, false);
    };

    // A loses its infrastructure interface only. Block its final Ethernet
    // announcements; the server withdrawal still travels over Thread.
    sim.SetInfraIfImpairmentHook([](const InfraIfPacketInfo &info, std::vector<uint8_t> &,
                                    PacketAction &action, void *ctx) {
        if (info.mSrcNodeId == static_cast<Node *>(ctx)->GetId()) action.mDrop = true;
    }, &first);
    SuccessOrQuit(otPlatInfraIfStateChanged(a, 1, false));
    stop(a);
    unsigned stopped = 0, absent = 0, committed = 0, offline = 0, stale = 0;
    for (unsigned ms = 100; ms <= 210000; ms += 100) {
        sim.AdvanceTime(100);
        VerifyOrQuit(first.Get<Mle::Mle>().IsRouter() && second.Get<Mle::Mle>().IsRouter() &&
                     peer.Get<Mle::Mle>().IsLeader() && !Live(first));
        Ip6::Prefix current;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(b, &current));
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(b, &omr, &preference));
        VerifyOrQuit(current == link && (omr == original || omr == winner));
        // Match apply() followed by poll_auto_discovery(): a changed
        // discovery epoch ends the opt-in even if Ethernet remains up.
        discovered_b.routes(current.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
        if (!stopped && discovered_b.discovery_epoch() != epoch) {
            VerifyOrQuit(renumber && omr == winner);
            stopped = ms;
            stop(b);
        }
        if (renumber) {
            if (!offline && !Advertised(peer, old) && !Advertised(peer, replacement) && !client.IsRunning())
                offline = ms;
            if (offline) {
                VerifyOrQuit(!Advertised(peer, old) && !Advertised(peer, replacement) &&
                             !client.IsRunning() && !Live(second));
                VerifyOrQuit(otSrpServerGetState(b) == OT_SRP_SERVER_STATE_DISABLED &&
                             !second.Get<Srp::AdvertisingProxy>().IsRunning());
                if (Complete(1) && resolvedAddress == address) stale += 100;
            }
            if (!absent && !ptr && !aaaa && !srv && !txt) absent = ms;
            if (absent) VerifyOrQuit(!ptr && !aaaa && !srv && !txt);
        } else {
            VerifyOrQuit(Advertised(peer, replacement) && Complete(1));
            if (!committed && client.IsRunning() && client.GetServerAddress() == replacement &&
                Live(second) && service.GetState() == Srp::Client::kRegistered) committed = ms;
        }
    }
    VerifyOrQuit(!Advertised(peer, old) && omr == winner);
    if (renumber) {
        VerifyOrQuit(stopped && offline && stale && absent && absent <= 180100);
        // A cold observer must not recover without a live publisher.
        SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), false, 1));
        Observe(lan);
        sim.AdvanceTime(5000);
        VerifyOrQuit(!ptr && !srv && !txt && !aaaa);
        // OLD is still assigned but deprecated. The restored publisher
        // must advertise the preferred NEW address, not just its old name.
        bool deprecated = false;
        for (auto *ip = otIp6GetUnicastAddresses(&peer.GetInstance()); ip; ip = ip->mNext)
            if (AsCoreType(&ip->mAddress) == address) deprecated = ip->mValid && !ip->mPreferred;
        VerifyOrQuit(deprecated && !client.IsRunning());
        address = PreferredAddress(peer, winner);
        Start(second); // Explicit fresh opt-in, no client-side add or restart.
    } else {
        VerifyOrQuit(!stopped && committed && Live(second));
        SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), false, 1));
        Observe(lan);
    }

    unsigned resolved = 0;
    for (unsigned ms = 100; ms <= 60000; ms += 100) {
        sim.AdvanceTime(100);
        if (client.IsRunning() && Live(second) && service.GetState() == Srp::Client::kRegistered && Complete(1)) {
            resolved = ms;
            break;
        }
    }
    VerifyOrQuit(resolved && resolvedAddress == address &&
                 client.GetServerAddress().GetAddress() == second.Get<Mle::Mle>().GetMeshLocalEid() &&
                 client.GetServerAddress().GetPort() == second.Get<Srp::Server>().GetPort() &&
                 client.GetHostInfo().GetState() == Srp::Client::kRegistered &&
                 Advertised(peer, client.GetServerAddress()));
    Deliver(sim, second, peer, 1);
    SuccessOrQuit(client.RemoveHostAndServices(true));
    sim.AdvanceTime(15000);
    VerifyOrQuit(!Live(second) && !ptr && !srv && !txt && !aaaa);
    sim.SetInfraIfImpairmentHook(nullptr);
    printf("cable stopped=%u offline=%u stale=%u absent=%u committed=%u resolved=%u\n",
           stopped, offline, stale, absent, committed, resolved);
    puts(renumber ? "PASS  OMR change withdraws discovery until explicit opt-in on the survivor" :
                    "PASS  shared OMR preserves survivor discovery after cable loss");
}
