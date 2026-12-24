#pragma once

// Restore after expiry or while both addresses still answer.
// The fixture starts Thread and the routing manager explicitly. No join or
// provisioning is permitted here, and the previous instance no longer exists.
static void Restore(Core &sim, Node &leader, Node &a, Node &b, Node &child, Probes &probes,
                    const otOperationalDatasetTlvs &saved, bool automatic, bool radioOnly, unsigned oldLow = 0)
{
    sim.SetInfraIfImpairmentHook(nullptr);
    const auto partition = otThreadGetPartitionId(&leader.GetInstance());
    const auto bid = otThreadGetRloc16(&b.GetInstance());
    auto now = [&]() { return sim.GetNow().GetValue(); };
    const unsigned power = now();
    a.SetPowered(true);
    auto *ot = &a.GetInstance();
    otOperationalDatasetTlvs restored{};
    SuccessOrQuit(otDatasetGetActiveTlvs(ot, &restored));
    VerifyOrQuit(saved.mLength && saved.mLength == restored.mLength &&
                 !memcmp(saved.mTlvs, restored.mTlvs, saved.mLength));
    a.AllowList(leader);
    a.AllowList(b);
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (radioOnly) otTrelSetEnabled(ot, false);
    VerifyOrQuit(otTrelIsEnabled(ot) == !radioOnly);
#endif
    SuccessOrQuit(otIp6SetEnabled(ot, true));
    SuccessOrQuit(otThreadSetEnabled(ot, true));
    auto stable = [&]() {
        VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && b.Get<Mle::Mle>().IsRouter() &&
                     child.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&child.GetInstance()).mRxOnWhenIdle);
        for (Node *node : {&leader, &b, &child})
            VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == partition);
    };
    auto overlapAddress = [&]() {
        Ip6::Address prior;
        VerifyOrQuit(Address(child, original, &prior) == Deprecated && prior == probes.oldAddr);
    };
    if (oldLow) overlapAddress();
    unsigned router = 0;
    while (!router || now() - router < 3000) {
        VerifyOrQuit(now() - power < 210000);
        sim.AdvanceTime(100);
        stable();
        if (oldLow) overlapAddress();
        Ip6::Address peer;
        VerifyOrQuit(Favored(b, replacement) && Published(leader, replacement, bid) &&
                     Address(child, replacement, &peer) == Preferred && peer == probes.newAddr);
        otRouterInfo neighbor{};
        if (a.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(ot) == partition &&
            otThreadGetRouterInfo(ot, bid, &neighbor) == OT_ERROR_NONE &&
            neighbor.mLinkEstablished && neighbor.mLinkQualityIn && neighbor.mLinkQualityOut) {
            if (!router) router = now();
        } else {
            router = 0;
        }
    }
    const unsigned enable = now();
    const auto aid = otThreadGetRloc16(ot);
    if (automatic) {
        SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
        Ip6::Prefix local;
        SuccessOrQuit(otBorderRoutingGetOmrPrefix(ot, &local));
        VerifyOrQuit(local == original);
        SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
    } else {
        Start(a, original, OT_ROUTE_PREFERENCE_HIGH);
    }

    const auto &winner = automatic ? replacement : original;
    const auto &loser = automatic ? original : replacement;
    unsigned converged = 0, deprecated = 0, removed = 0, revived = 0;
    Ip6::Address preferred;
    for (unsigned elapsed = 100; elapsed <= 390000; elapsed += 100) {
        sim.AdvanceTime(100);
        stable();
        VerifyOrQuit(a.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(ot) == partition &&
                     otThreadGetRloc16(ot) == aid);
        Ip6::Address current, previous;
        auto live = Address(child, winner, &current);
        auto retired = Address(child, loser, &previous);
        if (automatic) {
            VerifyOrQuit(live == Preferred && current == probes.newAddr);
            if (!oldLow || removed) {
                VerifyOrQuit(retired == Absent);
            } else if (retired == Absent) {
                VerifyOrQuit(now() - oldLow >= 299900 && now() - oldLow <= 300100);
                removed = now();
            } else {
                VerifyOrQuit(retired == Deprecated && previous == probes.oldAddr);
            }
        } else {
            if (oldLow) {
                VerifyOrQuit(live != Absent && current == probes.oldAddr);
                if (revived) VerifyOrQuit(live == Preferred);
                if (!revived && live == Preferred) revived = now();
            }
            if (retired != Absent) VerifyOrQuit(previous == probes.newAddr && !removed);
            if (!deprecated && retired == Deprecated) deprecated = now();
            if (!removed && retired == Absent) {
                VerifyOrQuit(deprecated && now() - deprecated >= 299900 && now() - deprecated <= 300100);
                removed = now();
            }
        }
        bool ready = live == Preferred && (automatic || retired != Preferred) &&
                     Published(leader, winner, automatic ? bid : aid) &&
                     !Published(leader, loser, automatic ? aid : bid) && Favored(a, winner) && Favored(b, winner);
        if (!converged && ready) {
            converged = now();
            preferred = current;
            // A reclaimed prefix must also revive the child address cached before the cut.
            if (!automatic) VerifyOrQuit(preferred == probes.oldAddr);
        }
        if (converged) VerifyOrQuit(ready && current == preferred);
        if (oldLow && automatic && elapsed == 50000) {
            overlapAddress();
            probes.Send(leader, 7, &probes.oldAddr);
        }
        if (elapsed == 60000) {
            VerifyOrQuit(converged);
            if (oldLow && automatic) VerifyOrQuit(probes.received[7]);
        }
        if (elapsed == 70000) probes.Send(leader, 8, &preferred);
        if (elapsed == 80000) {
            VerifyOrQuit(probes.received[8]);
            if (!automatic) probes.Send(leader, 9, &probes.newAddr);
        }
        if (elapsed == 90000 && !automatic) VerifyOrQuit(probes.received[9]);
        if (elapsed == 350000) {
            VerifyOrQuit((automatic && !oldLow) || removed);
            probes.Send(leader, 10, automatic ? &probes.oldAddr : &probes.newAddr);
        }
        if (elapsed == 360000) {
            VerifyOrQuit(!probes.received[10]);
            probes.Send(leader, 11, &preferred);
        }
        if (elapsed == 370000) {
            Ip6::Address gateway;
            VerifyOrQuit(probes.received[11] && Address(a, winner, &gateway) == Preferred);
            probes.Send(leader, 12, &gateway);
        }
    }
    VerifyOrQuit(probes.received[12]);
    if (oldLow) {
        VerifyOrQuit(automatic || (revived && revived < oldLow + 300000));
        printf("overlap revived_ms=%u\n", revived);
    }
    printf("restore power_ms=%u router_ms=%u enable_ms=%u converge_ms=%u removed_ms=%u\n",
           power, router, enable, converged, removed);
    puts("PASS  restored gateway and sleepy child reachable after power return");
}
