// A host follows the first positive RIO after a manager restart. Ethernet
// next hop and a 500 ms route-install cadence are controlled inputs.
struct RioProbe
{
    Trial::Path &via;
    unsigned received = 0;
    bool attempted = false, accepted = false;
    unsigned restart = 0, beforeRx = 0;

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &p = *static_cast<RioProbe *>(ctx);
        auto &t = p.via.trial;
        const unsigned previous = t.mediumRio;
        Trial::Observe(info, bytes, action, &t);
        if (p.restart && !previous && t.mediumRio)
        {
            VerifyOrQuit(t.mediumRio == Now());
            if (initialRa.gateway == &t.old.GetInstance()) initialRa.onWire = true;
            p.beforeRx = otIp6GetBorderRoutingCounters(&t.live.GetInstance())->mRaRx;
        }
        if (info.mSrcNodeId != t.lan.GetId() || bytes.size() != t.bytes ||
            bytes[6] != 58 || bytes[40] != 128) return;
        // Never let Nexus fan this request out to the second gateway.
        action.mDrop = true;
        VerifyOrQuit(!p.attempted && bytes[7] == 64 && bytes[45] == 123 && bytes[47] == t.seq &&
                     !memcmp(bytes.data() + 8, &t.host, 16) && !memcmp(bytes.data() + 24, &t.dst, 16));
        p.attempted = true;
        p.accepted = t.Inject(p.via, bytes.data());
    }

    static void Receive(void *ctx, const Ip6::Address &source, uint16_t id, uint16_t seq)
    {
        auto &p = *static_cast<RioProbe *>(ctx);
        auto &t = p.via.trial;
        VerifyOrQuit(t.delivered && !p.received && source == t.dst && id == 123 && seq == t.seq);
        p.received = Now();
    }
};

static void FirstRio(Core &sim, Trial::Path &a, Trial::Path &b, const char *arm)
{
    const bool wait = !strcmp(arm, "installed");
    const bool cancel = !strcmp(arm, "gate-cancel");
    const bool stop = !strcmp(arm, "gate-notify-stop");
    const bool replace = !strcmp(arm, "gate-notify-replace");
    const bool alternate = stop || cancel || !strcmp(arm, "survivor");
    const bool wake = !strcmp(arm, "wake-early") || !strcmp(arm, "wake-delayed");
    const bool delayed = !strcmp(arm, "delayed") || !strcmp(arm, "wake-delayed");
    const bool checkOutput = !strcmp(arm, "gate-confirm") || !strcmp(arm, "gate-notify-confirm");
    const bool drop = checkOutput || !strcmp(arm, "gate-drop") || !strcmp(arm, "gate-notify-drop");
    const bool lost = !strcmp(arm, "gate-lost") || !strcmp(arm, "gate-notify-lost");
    const bool inject = cancel || lost || !strcmp(arm, "gate-fail") || !strcmp(arm, "gate-notify-fail");
    const bool lose = drop || lost;
    const bool retire = !strncmp(arm, "retire-", 7);
    const bool notify = retire || !strncmp(arm, "gate-notify", 11);
    const bool sample = notify || !strncmp(arm, "gate-wake", 9);
    const char *validation = sample && !retire ? arm + (notify ? 11 : 9) : "";
    if (sample && !stop && !replace && !inject && !drop) VerifyOrQuit(!*validation || !strcmp(validation, "-dad") || !strcmp(validation, "-slow"));
    const bool gated = sample || inject || drop || !strcmp(arm, "gate") || !strcmp(arm, "gate-dad") || !strcmp(arm, "gate-slow");
    const unsigned extra = (!strcmp(arm, "dad") || !strcmp(arm, "gate-dad") || !strcmp(validation, "-dad")) ? 1000 :
                           (!strcmp(arm, "slow") || !strcmp(arm, "gate-slow") || !strcmp(validation, "-slow")) ? 12000 : 0;
    VerifyOrQuit(wait || alternate || delayed || wake || extra || gated || !strcmp(arm, "early"));
    auto &t = a.trial;
    auto *ot = &a.node.GetInstance();
    RioProbe p{alternate ? b : a};
    sim.SetInfraIfImpairmentHook(RioProbe::Observe, &p);
    t.lan.mInfraIf.SetEchoReplyHandler(RioProbe::Receive, &p);
    t.sendToLan = true;
    t.seq = 1;
    t.zeroRio = 0;
    t.stopped = Now();
    a.api.routes(nullptr, nullptr);
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, false));
    SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, false));
    sim.AdvanceTime(4500);
    VerifyOrQuit(t.zeroRio == 1 && t.withdrawal == t.stopped && t.Hop() == otThreadGetRloc16(&b.node.GetInstance()));
    t.stopped = t.mediumRio = 0;
    const unsigned start = Now();
    p.restart = start;
    if (gated)
    {
        initialRa.notify = notify;
        initialRa.sample = sample;
        initialRa.gateway = ot;
        initialRa.start = start;
        initialRa.inject = inject;
        initialRa.drop = drop;
        initialRa.checkOutput = checkOutput;
    }
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
    SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, true));
    const auto *counters = otIp6GetBorderRoutingCounters(ot);
    const unsigned failures = counters->mRaTxFailure, successes = counters->mRaTxSuccess;
    unsigned nextPoll = 0;
    unsigned installed = 0, advertised = 0, qualified = 0, restored = 0;
    for (unsigned ms = 0; ms <= (inject || drop || replace ? 46000 : 16000 + extra); ++ms)
    {
        if (cancel && initialRa.failed && ms == initialRa.failed + 500)
        {
            // Stop during the pending policy retry. The failed send prepared
            // OMR options, so shutdown must still invalidate those options.
            VerifyOrQuit(!t.mediumRio && counters->mRaTxFailure == failures + 1 &&
                         counters->mRaTxSuccess == successes);
            t.stopped = Now();
            initialRa.installed = false;
            a.api.routes(nullptr, nullptr);
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, false));
            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, false));
            sim.AdvanceTime(1000);
            VerifyOrQuit(t.lan.mInfraIf.HasAddress(t.host) && t.Send(b, true));
            sim.AdvanceTime(5000);
            VerifyOrQuit(otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED &&
                         otBorderRoutingGetState(&b.node.GetInstance()) == OT_BORDER_ROUTING_STATE_RUNNING &&
                         initialRa.allowed == initialRa.failed && !initialRa.skipped && !t.mediumRio &&
                         t.zeroRio == 2 && t.withdrawal == t.stopped &&
                         counters->mRaTxFailure == failures + 1 && counters->mRaTxSuccess == successes + 1);
            printf("cancel failed=%u stopped=%u end=%u errors=%u success=%u skipped=%u\n",
                   initialRa.failed, ms, Now() - start, counters->mRaTxFailure - failures,
                   counters->mRaTxSuccess - successes, initialRa.skipped);
            break;
        }
        if (replace && installed && ms == installed + 5000)
        {
            VerifyOrQuit(!t.mediumRio && !initialRa.allowed && initialRa.stale && initialRa.retry);
            Ip6::Prefix link, omr;
            otRoutePreference pref;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
            VerifyOrQuit(link.GetLength() == 64 && t.host.MatchesPrefix(link) && omr == t.omr);
            const unsigned previous = a.api.discovery_epoch();
            a.api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
            initialRa.epoch = a.api.discovery_epoch();
            VerifyOrQuit(initialRa.epoch != previous);
            restored = ms;
            printf("gate_restore ms=%u stale=%u\n", ms, initialRa.stale);
        }
        if (lose && initialRa.failed && !restored)
        {
            if (initialRa.installed)
            {
                VerifyOrQuit(ms == initialRa.failed + unsigned(notify) && !t.mediumRio &&
                             counters->mRaTxFailure == failures + inject &&
                             counters->mRaTxSuccess == successes + drop);
                a.api.routes(nullptr, nullptr);
                initialRa.installed = false;
            }
            if (ms == initialRa.failed + 25000)
            {
                Ip6::Prefix link, omr;
                otRoutePreference pref;
                SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
                SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
                VerifyOrQuit(link.GetLength() == 64 && t.host.MatchesPrefix(link) && t.omr == omr);
                a.api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
                initialRa.installed = true;
                restored = ms;
            }
        }
        if (!advertised && t.mediumRio)
        {
            advertised = t.mediumRio - start;
            VerifyOrQuit(counters->mRaTxFailure == failures + inject && counters->mRaTxSuccess == successes + 1 + drop);
            // An installation-triggered evaluation can emit after this loop's
            // advertisement check. Confirm B received the packet before probing.
            VerifyOrQuit((ms == advertised || (notify && ms == advertised + 1)) &&
                         otIp6GetBorderRoutingCounters(&b.node.GetInstance())->mRaRx == p.beforeRx + 1);
        }
        // A blocked policy attempt can wake the worker before output.
        // Resume periodic checks from the sample that started validation.
        const bool due = sample && !qualified && initialRa.due && ms == initialRa.due;
        if (!installed && (ms == nextPoll || due || (wake && advertised && ms == advertised + 10)))
        {
            nextPoll = ms + 500;
            Ip6::Prefix link, omr;
            otRoutePreference pref;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
            if (link.GetLength() && omr.GetLength())
            {
                VerifyOrQuit(ms && link.GetLength() == 64 && t.host.MatchesPrefix(link) && t.omr == omr);
                if (!qualified)
                {
                    qualified = ms;
                    if (sample) printf("gate_prefix ms=%u\n", ms);
                }
                // Model tentative address time separately from polling.
                if (ms >= qualified + extra)
                {
                    a.api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
                    installed = ms;
                    if (gated) initialRa.installed = true;
                    if (notify)
                    {
                        VerifyOrQuit(initialRa.retry && !t.mediumRio);
                        auto retry = initialRa.retry;
                        initialRa.retry = nullptr;
                        retry(ot);
                        printf("gate_notify ms=%u\n", ms);
                        if (replace)
                        {
                            initialRa.routes = &a.api;
                            initialRa.epoch = a.api.discovery_epoch();
                            omr.mPrefix.mFields.m8[7] ^= 1;
                            a.api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
                            VerifyOrQuit(initialRa.epoch != a.api.discovery_epoch());
                        }
                        if (stop)
                        {
                            t.stopped = Now();
                            initialRa.installed = false;
                            a.api.routes(nullptr, nullptr);
                            SuccessOrQuit(otBorderRoutingSetEnabled(ot, false));
                            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, false));
                            sim.AdvanceTime(1000);
                            VerifyOrQuit(t.lan.mInfraIf.HasAddress(t.host) && t.Send(b, true));
                            sim.AdvanceTime(5000);
                            VerifyOrQuit(!initialRa.allowed && !initialRa.retry && !t.mediumRio &&
                                         otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED &&
                                         counters->mRaTxFailure == failures);
                            printf("gate_stop ms=%u end=%u success=%u zero=%u\n", ms, Now()-start,
                                   counters->mRaTxSuccess-successes, t.zeroRio);
                            break;
                        }
                    }
                }
            }
        }
        if (retire && advertised && ms == advertised + 1)
        {
            VerifyOrQuit(initialRa.blocked && initialRa.allowed == advertised && initialRa.onWire);
            RioRetire flow{a};
            flow.Run(sim, b, arm + 7, start, installed, advertised);
            initialRa = {};
            return;
        }
        if (!t.sentAt && advertised && ms >= advertised + (delayed ? 250 : 1) && (!wait || installed))
        {
            VerifyOrQuit(t.lan.mInfraIf.HasAddress(t.host) && t.Send(p.via, true));
        }
        sim.AdvanceTime(1);
        if ((inject || drop) && (!lose || restored) && t.sentAt && Now() - t.sentAt >= 1500) break;
    }
    const unsigned first = gated ? initialRa.first : advertised;
    VerifyOrQuit(first >= 9000 && first < 10000 && qualified >= first && qualified - first < 500 &&
                 installed == qualified + extra && p.attempted);
    if (gated)
    {
        if (inject && !cancel)
        {
            printf("failure ms=%u restored=%u skipped=%u retry=%u allowed=%u\n",
                   initialRa.failed, restored, initialRa.skipped, advertised, initialRa.allowed);
            fflush(stdout);
            VerifyOrQuit(initialRa.failed >= installed && initialRa.failed < advertised &&
                         (lose ? restored == initialRa.failed + 25000 && initialRa.skipped : !initialRa.skipped));
        }
        if (drop)
        {
            VerifyOrQuit(initialRa.onWire && initialRa.failed >= installed && restored == initialRa.failed + 25000 &&
                         (checkOutput ? initialRa.skipped && advertised >= restored :
                                        !initialRa.skipped && advertised > initialRa.failed && advertised < restored));
            printf("drop ms=%u restored=%u skipped=%u errors=%u success=%u\n", initialRa.failed, restored,
                   initialRa.skipped, counters->mRaTxFailure - failures, counters->mRaTxSuccess - successes);
        }
        if (replace) VerifyOrQuit(restored && advertised >= restored && !initialRa.retry);
        if (stop) VerifyOrQuit(initialRa.blocked == 1 && !advertised);
        else VerifyOrQuit(initialRa.blocked && initialRa.allowed >= installed &&
                     (cancel ? initialRa.failed && !advertised :
                      initialRa.allowed == (drop && !checkOutput ? initialRa.failed : advertised)));
        printf("gate first=%u blocked=%u allowed=%u\n", first, initialRa.blocked, initialRa.allowed);
        initialRa = {};
    }
    unsigned sent = t.sentAt - start;
    VerifyOrQuit(p.accepted == (alternate || sent >= (restored ? restored : installed)) && t.reached == p.accepted &&
                 t.delivered == !!p.received && (!t.reached || t.selected == t.returned));
    printf("first_rio arm=%s advertised=%u installed=%u sent=%u accepted=%u peer=%u return=%c emitted=%u received=%u\n",
           arm, advertised, installed, sent, p.accepted, t.reached,
           t.returned == 0xffff ? '-' : t.returned == otThreadGetRloc16(ot) ? 'A' : 'B', t.delivered, !!p.received);
    sim.SetInfraIfImpairmentHook(nullptr);
    t.lan.mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
    for (auto *path : {&a, &b}) otIp6SetReceiveCallback(&path->node.GetInstance(), nullptr, nullptr);
}
