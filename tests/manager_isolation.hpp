#ifdef OPENBR_WEIGHT_WIRE
#include "manager_transit.hpp"
#include "manager_return.hpp"
#include "manager_four.hpp"
#include "manager_contact.hpp"
#include "manager_silence.hpp"
#include "manager_second.hpp"
#endif

// The permanent-loss harness assumes a single promotion. Stop its
// callbacks and polling while both routing managers handle the merge.
static void Isolation(Core &sim, Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live,
                      unsigned seconds, const char *custom, const char *transit, Echo &echo, bool gate, unsigned renumber, bool waitRoute)
{
    otRemoveStateChangeCallback(leader.ot, Gateway::Changed, &leader);
    otRemoveStateChangeCallback(live.ot, Gateway::Changed, &live);
    otInstance *p = &peer.GetInstance();
    otOperationalDatasetTlvs original{}, current{};
    SuccessOrQuit(otDatasetGetActiveTlvs(p, &original));
    const auto age = b.Get<RouterTable>().GetLeaderAge();
    const auto initial = otThreadGetPartitionId(leader.ot);
    VerifyOrQuit(!sim.GetRadioModel().IsTimedMode());
    for (auto *node : {&a, &b, &peer})
    {
        VerifyOrQuit(node->GetPositionX() == 0 && node->GetPositionY() == 0 && node->GetPositionZ() == 0 &&
                     node->GetRadioRange() == 0);
        if (seconds) node->SetRadioRange(5);
        VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == initial);
    }
    const unsigned restore = seconds * 1000;
    if (restore) a.SetPosition(10, 0);
    unsigned attach = 0, promoted = 0, overlap = 0, lastOverlap = 0, stable = 0;
    // A wall-clock timeout cannot distinguish a slow host from an endless
    // NetData feedback loop. Bound notifications per node per simulated ms.
    struct Guard
    {
        unsigned tick = 0, count = 0;
        char node;
        Node *survivor = nullptr;
        Ip6::Prefix local;
        static void Changed(otChangedFlags flags, void *context)
        {
            if (!(flags & OT_CHANGED_THREAD_NETDATA)) return;
            auto &guard = *static_cast<Guard *>(context);
            if (guard.tick != Now())
            {
                guard.tick = Now();
                guard.count = 0;
            }
            ++guard.count;
            if (guard.survivor && guard.count >= 16 && guard.count <= 23)
            {
                auto *ot = &guard.survivor->GetInstance();
                Ip6::Prefix favored;
                otRoutePreference pref;
                int choice = otBorderRoutingGetFavoredOmrPrefix(ot, &favored, &pref) == OT_ERROR_NONE
                                 ? int(favored == guard.local) : -1;
                printf("burst tick_ms=%u count=%u version=%u role=%u partition=%u local_favored=%d local_published=%d\n",
                       guard.tick, guard.count, unsigned(otNetDataGetVersion(ot)), unsigned(otThreadGetDeviceRole(ot)),
                       unsigned(otThreadGetPartitionId(ot)), choice,
                       Published(*guard.survivor, otThreadGetRloc16(ot), guard.local));
            }
            if (guard.count == 1024)
            {
                printf("stall node=%c tick_ms=%u netdata=%u\n", guard.node, guard.tick, guard.count);
                exit(3);
            }
        }
    } guards[3];
    unsigned index = 0;
    for (auto *ot : {leader.ot, live.ot, p})
    {
        guards[index].node = "ABP"[index];
        if (ot == live.ot)
        {
            guards[index].survivor = &b;
            SuccessOrQuit(otBorderRoutingGetOmrPrefix(ot, &guards[index].local));
        }
        SuccessOrQuit(otSetStateChangedCallback(ot, Guard::Changed, &guards[index]));
        ++index;
    }
    printf("start gap_s=%u timeout_s=%u age_s=%u tick_ms=%u\n", seconds,
           unsigned(otThreadGetNetworkIdTimeout(live.ot)), unsigned(age), Now());
#ifdef OPENBR_WEIGHT_WIRE
    AddressTimeline timeline;
    WeightIngress requests;
    ManagerReturn handoff;
    FourthRouter newcomer;
    const bool four = transit && !strncmp(transit, "four-", 5);
    if (four) transit += 5;
    QuietLeader observer;
    const bool second = transit && !strncmp(transit, "leader-", 7);
    if (second)
    {
        observer.intervene = !strncmp(transit, "leader-local", 12);
        if (!strncmp(transit, "leader-local-grace-", 19)) observer.threshold = 135000;
    }
    if (second) handoff.stop = "stop-staged";
    handoff.peerControl = transit && !strcmp(transit, "peer-return");
    if (transit && !strncmp(transit, "retry-", 6)) handoff.delay = atoi(transit + 6);
    handoff.survivor = transit && !strcmp(transit, "survivor-250");
    if (handoff.survivor) handoff.delay = 250;
    if (transit && !strncmp(transit, "stop-", 5)) handoff.stop = transit;
    if (handoff.stop && !second)
    {
        echo.cutUs = Core::Get().GetNowMicro64();
        const unsigned first = weight_wire_length_for(1);
        const bool mixed = first != weight_wire_length_for(2);
        if (mixed && getenv("OPENBR_WITHDRAW_TX")) WeightIngress::originUs = echo.cutUs;
        handoff.atWithdrawal = !strcmp(transit, "stop-snapshot");
        handoff.atWitness = !strcmp(transit, "stop-witness");
        handoff.rolling = !strcmp(transit, "stop-rolling");
        handoff.localWait = handoff.atWithdrawal || handoff.atWitness || handoff.rolling ||
                            !strcmp(transit, "stop-growth");
        handoff.waitForHop = !strcmp(transit, "stop-wait");
        handoff.fixedWait = !strcmp(transit, "stop-wait-fixed");
        handoff.early = !strcmp(transit, "stop-early") || !strcmp(transit, "stop-refresh-early");
        handoff.refresh = !strcmp(transit, "stop-refresh") || !strcmp(transit, "stop-refresh-early");
        handoff.adaptive = handoff.localWait || handoff.waitForHop || handoff.fixedWait || handoff.refresh || handoff.early ||
                           !strcmp(transit, "stop-adaptive");
        VerifyOrQuit(!handoff.adaptive || mixed);
        VerifyOrQuit(!four || mixed);
        if (mixed) printf("withdraw_payload bytes=%s\n", first == 48 ? "small-first" : "large-first");
        else printf("withdraw_payload bytes=%u\n", first - 48);
        printf("withdraw_phase us=%u\n", unsigned(echo.cutUs % 1000));
    }
    if (transit && !strcmp(transit, "stop-retry")) handoff.delay = 750;
    // Only the explicitly allowed withdrawal delays reach this point.
    if (transit && !strncmp(transit, "stop-retry-", 11)) handoff.delay = atoi(transit + 11);
    handoff.checked = handoff.stop || handoff.delay || handoff.peerControl || (transit && !strcmp(transit, "checked-return"));
    const bool returning = handoff.checked || (transit && !strcmp(transit, "fixed-return"));
    const unsigned cut = Now();
#ifdef OPENBR_CONTACT
    observer.contact.foreign = second && !strncmp(transit, "leader-foreign-", 15);
    observer.proof = observer.contact.foreign || (second && !strncmp(transit, "leader-proof-", 13));
    if (observer.proof)
    {
        receiver = &b.Get<Mle::Mle>();
        observed = &observer.contact;
        observed->origin = cut;
        printf("contact_mode foreign=%d\n", observed->foreign);
    }
#endif
    if (returning)
    {
        echo.readyA = &handoff.installed;
        echo.cut = cut;
    }
    if (transit)
    {
        otIp6SetReceiveCallback(leader.ot, Echo::ReceiveA, &echo);
        echo.handler.mReceiveCallback = Echo::Observe;
        echo.handler.mContext = &echo;
        SuccessOrQuit(otIcmp6RegisterHandler(p, &echo.handler));
    }
#endif
    bool running = true;
    for (unsigned ms = 1; ms <= restore + 240000; ++ms)
    {
#ifdef OPENBR_WEIGHT_WIRE
        if (transit && (ms - 1) % 1000 == 0)
        {
            bool stopped = echo.stoppedB;
            if (returning) handoff.Probe(a, b, peer, leader, live, echo, requests, ms - 1, stable);
            else TransitProbe(a, b, peer, leader, live, echo, requests, transit, ms - 1, stable);
            if (four && !stopped && echo.stoppedB) newcomer.Join(sim, a, ms-1);
            if (second && !stopped && echo.stoppedB) observer.contact.Pin(b, live.omr, ms-1);
        }
        if (handoff.delay && (ms - 1) % 1000 == handoff.delay)
            handoff.Retry(a, b, peer, echo, ms - 1);
#endif
        const bool child = transit && a.Get<Mle::Mle>().IsChild();
        const bool peerChild = transit && peer.Get<Mle::Mle>().IsChild();
#ifdef OPENBR_WEIGHT_WIRE
        if (returning && peerChild) handoff.childLocator = otThreadGetRloc16(p);
#endif
        sim.AdvanceTime(1);
        if (peerChild && peer.Get<Mle::Mle>().IsRouter()) printf("router_peer ms=%u\n", ms);
        if (child && a.Get<Mle::Mle>().IsRouter()) printf("router_a ms=%u\n", ms);
#ifdef OPENBR_WEIGHT_WIRE
        if (four) newcomer.Poll(a, ms);
        if (returning)
        {
            if (peerChild && peer.Get<Mle::Mle>().IsRouter()) handoff.peerUpgrade = ms;
            handoff.Poll(leader, live, peer, ms, running);
            if (second) observer.Poll(live, ms);
        }
#endif
        // Model just the role eligibility rule, at 1 ms resolution. This
        // omits the firmware worker's additional qualification delays.
        if (gate && lab_role_allowed(otThreadGetDeviceRole(leader.ot), true) != running)
        {
            running = !running;
            SuccessOrQuit(otBorderRoutingSetEnabled(leader.ot, running));
            SuccessOrQuit(otPlatInfraIfStateChanged(leader.ot, 1, running));
            printf("gate ms=%u running=%d role=%u\n", ms, running, unsigned(otThreadGetDeviceRole(leader.ot)));
        }
        if (ms == 5000) otBorderRoutingClearRoutePreference(live.ot);
        if (ms == restore)
        {
            if (custom)
            {
                Ip6::Prefix own;
                SuccessOrQuit(otBorderRoutingGetOmrPrefix(leader.ot, &own));
                VerifyOrQuit(!(own == live.omr));
                const auto &prefix = !strcmp(custom, "shared") ? live.omr : own;
                SuccessOrQuit(otBorderRoutingSetOmrConfig(leader.ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM,
                                                           &prefix, OT_ROUTE_PREFERENCE_LOW));
                printf("leader_omr=%s\n", custom);
            }
            a.SetPosition(0, 0);
            for (auto *node : {&a, &b, &peer}) node->SetRadioRange(0);
        }
#ifdef OPENBR_WEIGHT_WIRE
        if (renumber && ms >= restore) timeline.Poll(ms, renumber, waitRoute, b, leader, live, p, echo);
#endif
        if (!attach && b.Get<Mle::Mle>().IsAttaching()) attach = ms;
        const bool la = a.Get<Mle::Mle>().IsLeader(), lb = b.Get<Mle::Mle>().IsLeader();
        const bool lp = peer.Get<Mle::Mle>().IsLeader();
        if (lb && !promoted)
        {
            promoted = ms;
            printf("promotion ms=%u original=%d\n", ms, la);
        }
        const auto id = otThreadGetPartitionId(leader.ot);
        const auto router = otThreadGetLeaderRouterId(leader.ot);
        const bool shared = id == otThreadGetPartitionId(live.ot) && id == otThreadGetPartitionId(p) &&
                            router == otThreadGetLeaderRouterId(live.ot) && router == otThreadGetLeaderRouterId(p);
        if (la + lb + lp > 1)
        {
            ++overlap;
            lastOverlap = ms;
        }
        if (ms <= restore) VerifyOrQuit(la && id == initial);
        if (ms <= restore || !shared || la + lb + lp != 1 ||
            !a.Get<Mle::Mle>().IsAttached() || !b.Get<Mle::Mle>().IsAttached() || !peer.Get<Mle::Mle>().IsAttached())
            stable = 0;
        else
            ++stable;
    }
#ifdef OPENBR_WEIGHT_WIRE
    if (renumber) timeline.Finish(leader, live, echo);
    if (transit)
    {
        if (four) newcomer.Finish(a, original);
        if (returning) handoff.Finish(a, b, peer, echo, cut);
        VerifyOrQuit(requests.submitted + handoff.denied == 285);
        for (unsigned id = 1; id <= echo.sent; ++id)
            printf("transit id=%u arrival_ms=%u via=%c peer_ms=%d\n", id, echo.arrived[id] ? echo.arrived[id] - cut : 0,
                   echo.via[id] ? echo.via[id] : '-', echo.peerAt[id] ? int(echo.peerAt[id] - cut) : -1);
        if (second) SecondLoss(sim, a, b, peer, leader, live, handoff, requests, echo, running, transit, observer);
#ifdef OPENBR_CONTACT
        observed = nullptr;
        receiver = nullptr;
#endif
        echo.readyA = nullptr;
    }
#endif
    index = 0;
    for (auto *ot : {leader.ot, live.ot, p})
        otRemoveStateChangeCallback(ot, Guard::Changed, &guards[index++]);
    if (gate)
    {
        VerifyOrQuit(running && otBorderRoutingGetState(leader.ot) == OT_BORDER_ROUTING_STATE_RUNNING);
        Ip6::Prefix favored;
        otRoutePreference pref;
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(leader.ot, &favored, &pref));
        Ip6::Prefix other;
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(live.ot, &other, &pref));
        VerifyOrQuit(other == favored);
        bool valid = false, preferred = false, fresh = false;
        for (auto *addr = otIp6GetUnicastAddresses(p); addr; addr = addr->mNext)
        {
            if (addr->mAddressOrigin != OT_ADDRESS_ORIGIN_SLAAC) continue;
            if (otIp6IsAddressEqual(&addr->mAddress, &echo.dst))
            {
                valid = addr->mValid;
                preferred = addr->mPreferred;
            }
            if (AsCoreType(&addr->mAddress).MatchesPrefix(favored) && addr->mValid && addr->mPreferred)
                fresh = true;
        }
        VerifyOrQuit(fresh);
        printf("gate_end original_omr=%d valid=%d preferred=%d owner_a=%d owner_b=%d\n",
               favored == live.omr, valid, preferred,
               Published(peer, otThreadGetRloc16(leader.ot), favored),
               Published(peer, otThreadGetRloc16(live.ot), favored));
    }
    leader.CheckIdentity();
    live.CheckIdentity();
    SuccessOrQuit(otDatasetGetActiveTlvs(p, &current));
    VerifyOrQuit(lab_same_dataset(&current, &original));
    printf("isolation gap_s=%u timeout_s=%u age_s=%u attach_ms=%u promoted_ms=%u overlap_ms=%u "
           "last_overlap_ms=%u stable_ms=%u original=%d\n", seconds, unsigned(otThreadGetNetworkIdTimeout(live.ot)),
           unsigned(age), attach, promoted, overlap, lastOverlap, stable, a.Get<Mle::Mle>().IsLeader());
}
