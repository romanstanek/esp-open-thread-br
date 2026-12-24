#pragma once
#include "../main/forward.h"

// Separate the wait for a sleepy receiver from the trip back to Ethernet.
struct RestoreDelivery {
    CableEcho &echo;
    Node &child;
    unsigned polls = 0, received = 0, atChild = 0, pollsAtChild = 0;

    unsigned finalId = 12, lastReceived = 0;

    unsigned Polls() const { return child.Get<Mac::Mac>().GetCounters().mTxDataPoll; }

    static void Request(void *ctx, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &d = *static_cast<RestoreDelivery *>(ctx);
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoRequest ||
            !otIp6IsAddressEqual(&info->mPeerAddr, &d.echo.host)) return;
        static constexpr unsigned initial[] = {2, 4, 5, 6, 7, 8, 9, 10};
        const unsigned expected = d.received < sizeof(initial) / sizeof(initial[0]) ? initial[d.received] : d.finalId;
        VerifyOrQuit(d.echo.accepted && icmp.GetId() == d.echo.id && !icmp.GetSequence() &&
                     d.echo.id == expected && d.echo.id > d.lastReceived &&
                     otIp6IsAddressEqual(&info->mSockAddr, &d.echo.dst));
        d.lastReceived = d.echo.id;
        ++d.received;
        d.atChild = CableEcho::Now();
        d.pollsAtChild = d.Polls();
        if (d.echo.id > 4) return;
        printf("return child_id=%u delay_ms=%u polls=%u\n", d.echo.id, CableEcho::Now() - d.echo.sent,
               d.Polls() - d.polls);
    }
};

enum class GapRetry { None, Ready, Delayed, Advertisement, AfterPoll, Configured, Ten, Bounded, Report, Denied };

// Passive inspection only. A failed first lookup can outlive the LAN
// request window even after the parent learns the child's address.
static const char *ResolverState(Node &router, const Ip6::Address &target)
{
    otCacheEntryIterator it{};
    otCacheEntryInfo entry{};
    otError error;
    while ((error = otThreadGetNextCacheEntry(&router.GetInstance(), &entry, &it)) == OT_ERROR_NONE) {
        if (AsCoreType(&entry.mTarget) != target) continue;
        switch (entry.mState) {
        case OT_CACHE_ENTRY_STATE_QUERY: return "query";
        case OT_CACHE_ENTRY_STATE_RETRY_QUERY: return entry.mRampDown ? "eligible" : "waiting";
        case OT_CACHE_ENTRY_STATE_CACHED: return "cached";
        case OT_CACHE_ENTRY_STATE_SNOOPED: return "snooped";
        }
        VerifyOrQuit(false);
    }
    VerifyOrQuit(error == OT_ERROR_NOT_FOUND);
    return "none";
}

// B's router ID, the child's SLAAC addresses and the two Ethernet route
// lifetimes use independent clocks. Keep observing after the first minute.
static void SecondExpiry(Core &sim, Node &leader, Node &a, Node &b, Node &child, Probes &probes,
                         RestoreDelivery &delivery, bool automatic, unsigned failed, uint16_t bid, GapRetry retry,
                         const CableTrace &tap, unsigned latePoll)
{
    auto &echo = delivery.echo;
    const auto partition = otThreadGetPartitionId(&leader.GetInstance());
    const auto aid = otThreadGetRloc16(&a.GetInstance());
    unsigned released = 0, preferred = 0, deprecated = 0, removed = 0;
    unsigned installed = 0, registered = 0, sent = 0, pollsAtGap = 0;
    const bool delayed = retry == GapRetry::Delayed;
    const unsigned hold = retry == GapRetry::Ten ? 10000 : retry == GapRetry::Configured ? latePoll
                        : retry == GapRetry::AfterPoll ? 5000 : 0;
    const bool report = retry == GapRetry::Report || retry == GapRetry::Denied;
    lab_report_trace trace{};
    const bool allow = retry == GapRetry::Report;
    const bool bounded = retry == GapRetry::Bounded || report;
    const bool compare = bounded || retry == GapRetry::Ten;
    unsigned beforeSend = 0;
    if (compare) {
        echo.traceTx = true;
        printf("resolver timeout=%u initial=%u maximum=%u\n",
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_TIMEOUT),
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_INITIAL_RETRY_DELAY),
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_MAX_RETRY_DELAY));
    }
    // Keep the first ten LAN requests identical and skip the diagnostic
    // NEW probe for the polling experiment, even if an address gap occurs.
    const unsigned priorPolls = delivery.Polls();
    if (latePoll) {
        delivery.finalId = 11;
        auto &sender = child.Get<DataPollSender>();
        VerifyOrQuit(sender.GetExternalPollPeriod() == 5000);
        if (latePoll != 5000) SuccessOrQuit(sender.SetExternalPollPeriod(latePoll));
    }
    auto transmit = [&](unsigned ms) {
        if (tap.watchOld) {
            if (!latePoll) VerifyOrQuit(tap.oldAdvertisement > failed + deprecated);
            printf("trigger advertised_ms=%u sent_ms=%u preferred=%d registered=%d installed=%d\n",
                   tap.oldAdvertisement - failed, ms, !!preferred, !!registered, !!installed);
        }
        if (compare) printf("resolver id=%u state=%s\n", echo.id + 1, ResolverState(a, probes.oldAddr));
        sent = ms;
        beforeSend = delivery.received;
        delivery.polls = delivery.Polls();
        echo.Send(echo.a, probes.oldAddr);
    };
    for (unsigned ms = 60000; ms <= 2100000; ms += 100) {
        VerifyOrQuit(CableEcho::Now() == failed + ms && !b.IsPowered() && leader.Get<Mle::Mle>().IsLeader() &&
                     a.Get<Mle::Mle>().IsRouter() && child.Get<Mle::Mle>().IsChild() &&
                     !otThreadGetLinkMode(&child.GetInstance()).mRxOnWhenIdle);
        for (Node *node : {&leader, &a, &child})
            VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == partition);
        otRouterInfo info{};
        auto status = otThreadGetRouterInfo(&leader.GetInstance(), bid, &info);
        if (status == OT_ERROR_NOT_FOUND) {
            VerifyOrQuit(ms > 60000);
            if (!released) released = ms;
        } else VerifyOrQuit(status == OT_ERROR_NONE && !released);

        Ip6::Address oldAddr, newAddr;
        auto oldState = Address(child, original, &oldAddr);
        auto newState = Address(child, replacement, &newAddr);
        if (oldState == Preferred) {
            VerifyOrQuit(oldAddr == probes.oldAddr);
            if (!preferred && automatic) preferred = ms;
        } else VerifyOrQuit(automatic && !preferred && oldState == Absent);
        VerifyOrQuit(oldState == Preferred || newState != Absent);
        if (newState != Absent) VerifyOrQuit(newAddr == probes.newAddr && automatic && !removed);
        if (newState == Preferred) VerifyOrQuit(!deprecated);
        if (newState == Deprecated && !deprecated) deprecated = ms;
        if (latePoll && ms == 180000) {
            VerifyOrQuit(!tap.oldAdvertisement && !preferred && !deprecated);
            auto &sender = child.Get<DataPollSender>();
            printf("poll external_ms=%u keep_alive_ms=%u from_ms=60000 to_ms=180000 count=%u\n",
                   unsigned(sender.GetExternalPollPeriod()), unsigned(sender.GetKeepAlivePollPeriod()),
                   delivery.Polls() - priorPolls);
        }
        if (!latePoll && retry != GapRetry::None && !preferred && ms == deprecated) {
            VerifyOrQuit(Registered(leader, child, probes.newAddr));
            // Isolate missing OMR selection from loss of the LAN prefix.
            Ip6::Prefix link;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&a.GetInstance(), &link));
            VerifyOrQuit(link.mLength == 64 && echo.host.MatchesPrefix(link));
            echo.a.Sync(true);
            printf("gap start_ms=%u installed=%d old=%d new=%d\n", ms, echo.a.installed,
                   echo.a.installed && echo.a.omr == original, echo.a.installed && echo.a.omr == replacement);
            echo.Send(echo.a, probes.newAddr);
            pollsAtGap = delivery.Polls();
            probes.Send(leader, 13, &probes.newAddr);
        }
        if (retry != GapRetry::None && echo.id == delivery.finalId - 1) {
            // Observe registration and address preference independently of
            // advertisement-triggered sends. Only the readiness controls wait for both.
            if (latePoll || ms > deprecated) echo.a.Sync(true);
            if (echo.a.installed && echo.a.omr == original) {
                if (!installed) installed = ms;
            } else VerifyOrQuit(!installed);
            if (Registered(leader, child, probes.oldAddr)) {
                if (!registered) registered = ms;
            } else VerifyOrQuit(!registered);
            VerifyOrQuit(latePoll ? ms <= 600000 : ms <= deprecated + 20000);
            const bool sendNow = tap.watchOld
                ? tap.oldAdvertisement && failed + ms >= tap.oldAdvertisement + hold
                : installed && preferred && registered && (!delayed || ms >= deprecated + 10000);
            if (sendNow) {
                if (!latePoll) echo.Check(nullptr);
                VerifyOrQuit(delivery.received == 8);
                transmit(ms);
            }
        }
        // This intervention runs only for matched first-query failures.
        // Send once, independently of the cache state and the next LAN retry.
        if (report && echo.id == 11 && ms == sent + 9000) {
            VerifyOrQuit(echo.txDone && !echo.received && preferred && Registered(leader, child, probes.oldAddr));
            printf("before_report state=%s\n", ResolverState(a, probes.oldAddr));
            memcpy(trace.host, echo.host.mFields.m8, sizeof(trace.host));
            memcpy(trace.peer, probes.oldAddr.mFields.m8, sizeof(trace.peer));
            trace.start = true;
            discovered_a.report_control(&trace, CableEcho::Now());
            VerifyOrQuit(trace.ok && !trace.conflict);
            echo.service.Start(child, echo.lan, echo.host, probes.oldAddr, allow, discovered_a);
            echo.service.SendReport(child);
        }
        if (sent && ms == sent + 10000) {
            if (report && echo.id == 11) {
                auto &service = echo.service;
                VerifyOrQuit(service.sent == 1 && service.atRouter == 1 && service.emittedUdp == allow &&
                             service.atHost == allow && service.routerAt >= service.started &&
                             service.routerAt < failed + ms);
                printf("report sent_ms=%u router_ms=%u host_ms=%d allowed=%d\n",
                       service.started - failed, service.routerAt - failed,
                       allow ? int(service.started + service.received - failed) : -1, allow);
                trace.start = trace.ok = false;
                discovered_a.report_control(&trace, CableEcho::Now());
                VerifyOrQuit(trace.ok && !trace.conflict && trace.seen == 1 && trace.admitted == unsigned(allow) &&
                             trace.first_us == (service.routerAt - service.started) * 1000 && trace.elapsed_us == 1000000);
                printf("report_trace=end seen=%u admitted=%u first_us=%u elapsed_us=%u conflict=0\n",
                       trace.seen, trace.admitted, trace.first_us, trace.elapsed_us);
                service.Close(child);
            }
            if (!latePoll) {
                VerifyOrQuit(preferred && probes.received[13] && probes.delay[13] < preferred - deprecated);
                printf("gap preferred_ms=%u thread_ms=%u\n", preferred, probes.delay[13]);
            }
            if (tap.watchOld) {
                VerifyOrQuit(echo.accepted && (!compare || echo.txDone) && delivery.received - beforeSend <= 1);
                const bool reached = delivery.received != beforeSend;
                if (reached) VerifyOrQuit(delivery.atChild >= echo.sent && delivery.atChild < echo.sent + 10000);
                if (echo.received) {
                    VerifyOrQuit(reached && delivery.atChild <= echo.received);
                    echo.Check(&echo.a);
                } else echo.CheckUnresolved();
                printf("trigger accepted=1 child_ms=%d reply_ms=%d\n",
                       reached ? int(delivery.atChild - failed) : -1,
                       echo.received ? int(echo.received - failed) : -1);
                if (!bounded || echo.received || echo.id == 13) return;
                // Only the LAN reply determines whether to retry.
                VerifyOrQuit(echo.id == 11 || echo.id == 12);
                echo.a.Sync(true);
                VerifyOrQuit(echo.a.installed && echo.a.omr == original);
                registered = Registered(leader, child, probes.oldAddr) ? ms : 0;
                delivery.finalId = echo.id + 1;
                transmit(ms);
            } else {
                echo.Check(&echo.a);
                VerifyOrQuit(delivery.received == 9 && delivery.atChild >= echo.sent && delivery.atChild <= echo.received);
                printf("retry installed_ms=%u registered_ms=%u sent_ms=%u child_ms=%u delayed=%d\n",
                       installed, registered, sent, delivery.atChild - failed, delayed);
                printf("retry_polls before_send=%u through_delivery=%u\n", delivery.polls - pollsAtGap,
                       delivery.pollsAtChild - pollsAtGap);
                return;
            }
        }
        if (automatic && newState == Absent && !removed) {
            VerifyOrQuit(deprecated && ms - deprecated >= 299900 && ms - deprecated <= 300100);
            removed = ms;
        }
        if (ms == 2100000) break;
        sim.AdvanceTime(100);
    }
    VerifyOrQuit(retry == GapRetry::None); // Explicit probe trials must have observed a gap.
    VerifyOrQuit(released && (!automatic || (preferred && removed)) && Favored(a, original) &&
                 Published(leader, original, aid) && !Published(leader, replacement, bid) &&
                 !Published(leader, replacement, aid) && !Registered(leader, child, probes.newAddr) &&
                 Registered(leader, child, probes.oldAddr));
    printf("expiry release_ms=%u preferred_ms=%u deprecated_ms=%u removed_ms=%u\n",
           released, preferred, deprecated, removed);
    echo.a.Sync(true);
    VerifyOrQuit(echo.a.installed && echo.a.omr == original);
    echo.Send(echo.a, probes.newAddr);
    sim.AdvanceTime(10000);
    echo.Check(nullptr);
    echo.Send(echo.a, probes.oldAddr);
    sim.AdvanceTime(10000);
    echo.Check(&echo.a);
    VerifyOrQuit(delivery.received == 9 && delivery.atChild >= echo.sent && delivery.atChild <= echo.received);
}

// Restore after expiry or while both addresses still answer.
// The fixture starts Thread and the routing manager explicitly. No join or
// provisioning is permitted here, and the previous instance no longer exists.
static void Restore(Core &sim, Node &leader, Node &a, Node &b, Node &child, Probes &probes,
                    const otOperationalDatasetTlvs &saved, bool automatic, bool radioOnly, unsigned oldLow = 0,
                    Node *lan = nullptr, bool viaA = false, bool steer = false, bool secondCut = false,
                    GapRetry retry = GapRetry::None, unsigned latePoll = 0)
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
    CableEcho echo(lan, a, b);
    RestoreDelivery delivery{echo, child};
    Ip6::Icmp::Handler observe(RestoreDelivery::Request, &delivery);
    auto &ingress = viaA ? echo.a : echo.b;
    CableTrace tap{a.GetId(), b.GetId(), 0, false, echo};
    tap.down = false; // Only intercept LAN echo requests. Both gateways remain attached.
    unsigned checkpoint = 0, decision = 0, switched = 0;
    // The sleepy child's parent routes the return packet. Sample its
    // external route separately from the observed Ethernet reply.
    auto viaReturning = [&]() {
        uint16_t hop;
        SuccessOrQuit(leader.Get<NetworkData::Leader>().RouteLookup(preferred, echo.host, hop));
        VerifyOrQuit(hop == aid || hop == bid);
        return hop == aid;
    };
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
        if (lan && elapsed == 60000) {
            VerifyOrQuit(converged);
            printf("wired old=%s new=%s\n", probes.oldAddr.ToString().AsCString(), probes.newAddr.ToString().AsCString());
            echo.Start(preferred);
            SuccessOrQuit(child.Get<Ip6::Icmp>().RegisterHandler(observe));
            sim.SetInfraIfImpairmentHook(CablePacket, &tap);
        }
        if (lan && elapsed >= 60000) {
            if (decision && !switched && viaReturning()) switched = now();
            // Keep ingress fixed before expiry and at the first absent sample.
            // A denied request releases the single-flight harness on the next tick.
            const unsigned low = automatic ? oldLow : deprecated;
            if (now() == low + 288000 || now() == removed) {
                VerifyOrQuit(retired == (removed ? Absent : Deprecated));
                checkpoint = now();
                echo.a.Sync(true);
                echo.b.Sync(true);
                VerifyOrQuit(echo.a.omr == winner && echo.b.omr == winner);
                printf("wired checkpoint_ms=%u absent=%u\n", checkpoint, unsigned(removed != 0));
                const auto &target = automatic ? probes.oldAddr : probes.newAddr;
                echo.Send(ingress, target);
                if (!removed) probes.Send(leader, 7, &target);
            } else if (checkpoint && now() == checkpoint + 100) {
                echo.Check(nullptr);
                VerifyOrQuit(Registered(leader, child, preferred));
                printf("return request_ms=%u parent=%c\n", now(), viaReturning() ? 'A' : 'B');
                delivery.polls = delivery.Polls();
                echo.Send(ingress, preferred);
            } else if (checkpoint && now() == checkpoint + 10100) {
                if (!removed) {
                    VerifyOrQuit(probes.received[7] && retired == Deprecated);
                    printf("wired thread_loser_reply_ms=%u\n", probes.delay[7]);
                }
                VerifyOrQuit(echo.returned == &echo.a || echo.returned == &echo.b);
                echo.Check(echo.returned);
                if (!removed) {
                    VerifyOrQuit(!viaReturning() &&
                                 otBorderRoutingGetRoutePreference(&b.GetInstance()) == OT_ROUTE_PREFERENCE_MED);
                    decision = now();
                    if (steer) otBorderRoutingSetRoutePreference(&b.GetInstance(), OT_ROUTE_PREFERENCE_LOW);
                }
                checkpoint = 0;
            }
        }
        if (lan && elapsed < 350000) continue;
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
    if (lan) {
        VerifyOrQuit(echo.id == 4 && !echo.via && !checkpoint && delivery.received == 2);
        printf("return decision_ms=%u steer=%d switched_ms=%u\n", decision, steer, switched);
        if (secondCut) {
            VerifyOrQuit(viaA && viaReturning() == steer);
            const auto failed = now();
            unsigned selectedA = steer ? failed : 0;
            printf("second cut_ms=%u steer=%d\n", failed, steer);
            otIp6SetReceiveCallback(&b.GetInstance(), nullptr, nullptr);
            tap.watchOld = latePoll || retry == GapRetry::Advertisement || retry == GapRetry::AfterPoll;
            b.SetPowered(false);
            auto retries = [&]() { return leader.Get<Mac::Mac>().GetCounters().mTxDirectMaxRetryExpiry; };
            for (unsigned id = 5; id <= 10; ++id) {
                echo.a.Sync(true);
                VerifyOrQuit(echo.a.installed && echo.a.omr == winner && Registered(leader, child, preferred));
                const auto prior = retries();
                const bool selected = viaReturning();
                echo.Send(echo.a, preferred);
                for (unsigned tick = 0; tick < 100; ++tick) {
                    sim.AdvanceTime(100);
                    const bool choseA = viaReturning();
                    if (!selectedA && choseA) selectedA = now();
                    if (selectedA) VerifyOrQuit(choseA);
                    Ip6::Address peer;
                    VerifyOrQuit(!b.IsPowered() && leader.Get<Mle::Mle>().IsLeader() && a.Get<Mle::Mle>().IsRouter() &&
                                 child.Get<Mle::Mle>().IsChild() && Address(child, winner, &peer) == Preferred &&
                                 peer == preferred && Favored(a, winner));
                    for (Node *node : {&leader, &a, &child})
                        VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == partition);
                }
                VerifyOrQuit(echo.id == id && delivery.received == id - 2 && delivery.atChild >= echo.sent);
                printf("second id=%u via=A selected=%c child_ms=%u retries=%u reply_ms=%d\n",
                       id, selected ? 'A' : 'B', delivery.atChild - echo.sent, retries() - prior,
                       echo.received ? int(echo.received - echo.sent) : -1);
                if (!echo.received) echo.CheckUnresolved();
                else {
                    VerifyOrQuit(echo.attempted && echo.accepted && echo.returned == &echo.a && echo.emitted);
                    echo.via = nullptr;
                }
            }
            VerifyOrQuit(selectedA);
            printf("second parent_a_ms=%u\n", selectedA - failed);
            SecondExpiry(sim, leader, a, b, child, probes, delivery, automatic, failed, bid, retry, tap, latePoll);
        } else if (steer) {
            VerifyOrQuit(switched && viaReturning());
            otBorderRoutingClearRoutePreference(&b.GetInstance());
            VerifyOrQuit(otBorderRoutingGetRoutePreference(&b.GetInstance()) == OT_ROUTE_PREFERENCE_MED);
        }
        sim.SetInfraIfImpairmentHook(nullptr);
        SuccessOrQuit(child.Get<Ip6::Icmp>().UnregisterHandler(observe));
        otIp6SetReceiveCallback(&a.GetInstance(), nullptr, nullptr);
        if (!secondCut) otIp6SetReceiveCallback(&b.GetInstance(), nullptr, nullptr);
        lan->mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
    }
    if (oldLow) {
        VerifyOrQuit(automatic || (revived && revived < oldLow + 300000));
        printf("overlap revived_ms=%u\n", revived);
    }
    printf("restore power_ms=%u router_ms=%u enable_ms=%u converge_ms=%u removed_ms=%u\n",
           power, router, enable, converged, removed);
    puts("PASS  restored gateway and sleepy child reachable after power return");
}
