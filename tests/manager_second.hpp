#include "manager_scan.hpp"

// B withdrew its routing manager but is still Thread leader. Continue
// the same Ethernet stream through a second, independent radio cut.
static void SecondLoss(Core &sim, Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live,
                       ManagerReturn &handoff, WeightIngress &wire, Echo &echo, bool &running, const char *mode, QuietLeader &observer)
{
    const auto *suffix = strrchr(mode, '-') + 1;
    const unsigned away = !strcmp(suffix, "short") ? 90000 :
                          !strcmp(suffix, "119") ? 119000 :
                          !strcmp(suffix, "130") ? 130000 :
                          !strcmp(suffix, "135") ? 135000 :
                          !strcmp(suffix, "0") ? 0 : 150000;
    const bool hold = strcmp(mode, "leader-plain") != 0;
    const unsigned start = Now(), offset = start - echo.cut;
    const bool wake = !strncmp(mode, "leader-wake-", 12);
    const bool poll = !strncmp(mode, "leader-poll-", 12);
    const bool scan = poll || wake || !strncmp(mode, "leader-scan-", 12);
    ManagerScan monitor{a, live, start, wake};
    if (scan)
    {
        printf("scan_start wake=%d poll=%d\n", wake, poll);
        sim.SetInfraIfImpairmentHook(ManagerScan::Observe, &monitor);
    }
    auto *p = &peer.GetInstance();
    auto *ot = leader.ot;
    VerifyOrQuit(offset == Echo::kRegular * 1000 && echo.sent == Echo::kRegular && !echo.extra &&
                 running && handoff.installed && echo.stoppedB && leader.partition.stable &&
                 a.Get<Mle::Mle>().IsRouter() && b.Get<Mle::Mle>().IsLeader() &&
                 peer.Get<Mle::Mle>().IsRouter() && otThreadGetNetworkIdTimeout(ot) == 120 &&
                 otThreadGetNetworkIdTimeout(p) == 120);
    TransitState(a, b, peer, leader, live, echo, true);
    leader.partition.qualified_router = true;
    otThreadSetLocalLeaderWeight(ot, 66);
    const unsigned rx = otLinkGetCounters(live.ot)->mRxTotal;
    printf("second away_ms=%u hold=%u age_s=%u rx=%u\n", away, hold, a.Get<RouterTable>().GetLeaderAge(), rx);
    for (auto *node : {&a, &b, &peer}) node->SetRadioRange(5);
    b.SetPosition(10, 0);
    unsigned elected = 0, stable = 0, denied = 0, next = offset + 500, restarts = 0;
    // Keep the original 360 s window. The near-timeout controls can
    // still be partitioned at its end, so also observe a fixed tail.
    const unsigned duration = Echo::kExtension + (away == 119000 ? Echo::kFollowup : 0);
    for (unsigned ms = 0; ms < duration * 1000; ++ms)
    {
        if (ms == away)
        {
            VerifyOrQuit(otLinkGetCounters(live.ot)->mRxTotal == rx);
            VerifyOrQuit(b.Get<Mle::Mle>().IsLeader());
            if (!strcmp(mode, "leader-reattach"))
            {
                // Isolate the returning partition's effect. This is an
                // experimental Thread interface cycle, not a power loss.
                SuccessOrQuit(otThreadSetEnabled(live.ot, false));
                live.CheckIdentity();
                SuccessOrQuit(otThreadSetEnabled(live.ot, true));
            }
            printf("second_restore ms=%u role=%d rx=%u\n", ms, otThreadGetDeviceRole(live.ot), rx);
            b.SetPosition(0, 0);
            for (auto *node : {&a, &b, &peer}) node->SetRadioRange(0);
        }
        if (!(ms % 1000))
        {
            unsigned id = ++echo.sent;
            if (handoff.installed || wire.holding) wire.Ping(a, echo.dst, echo.src, id, offset + ms);
            else
            {
                weight_wire_routes(nullptr);
                VerifyOrQuit(!weight_wire_ping(id, offset + ms));
                weight_wire_routes(live.omr.mPrefix.mFields.m8);
                ++wire.cancelled;
                wire.sent = id;
                ++denied;
            }
            printf("second_send id=%u a=%d b=%d p=%d ready=%d held=%d visible=%d\n", id,
                   otThreadGetDeviceRole(ot), otThreadGetDeviceRole(live.ot), otThreadGetDeviceRole(p),
                   handoff.installed, wire.holding, ManagerReturn::Visible(leader, live, peer));
        }
        auto role = otThreadGetDeviceRole(ot);
        sim.AdvanceTime(1);
        const unsigned now = offset + ms + 1;
        observer.Poll(live, now);
        const auto current = otThreadGetDeviceRole(ot);
        if (current != role) printf("second_role ms=%u role=%d\n", ms+1, current);
        if (current == OT_DEVICE_ROLE_LEADER && !elected)
        {
            elected = ms + 1;
            leader.CheckIdentity();
            next = now;
            if (hold && role == OT_DEVICE_ROLE_ROUTER && handoff.installed &&
                otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
                lab_takeover(&leader.partition, otThreadGetPartitionId(ot), now))
            {
                lab_neighbor_ready(ot, true, now, leader.retained, &leader.partition);
                wire.Hold(now);
            }
        }
        if (monitor.due && ms+1 >= monitor.due)
        {
            printf("scan_wake ms=%u next=%u\n", ms+1, next-offset);
            monitor.due = 0;
            next = now;
        }
        if (now >= next || current != role)
        {
            const bool wasRunning = running;
            handoff.Poll(leader, live, peer, now, running, true);
            if (scan) monitor.Sample(ms+1, wasRunning, running, handoff.installed);
            if (handoff.installed && leader.partition.retry_until_ms &&
                lab_retry_queries(ot, &live.omr, now, leader.retained, &leader.partition)) ++restarts;
            next = now + (lab_retry_due(&leader.partition, now) ? 100 : 500);
            if (poll && monitor.restarted)
            {
                const unsigned elapsed = ms + 1 - monitor.restarted;
                if (elapsed >= 9000 && elapsed < 10000) next = now + 100;
            }
        }
        if (wire.holding)
        {
            if (ms + 1 >= elected + LAB_ELECTION_MS) wire.Cancel(now);
            else if (handoff.installed && !leader.partition.election_until_ms && !leader.partition.missing_until_ms)
                wire.Release(a, echo.dst, echo.src, now);
        }
        leader.partition.qualified_router = current == OT_DEVICE_ROLE_ROUTER && handoff.installed;
        uint8_t weight = leader.partition.qualified_router ? 66 : 65;
        if (otThreadGetLocalLeaderWeight(ot) != weight) otThreadSetLocalLeaderWeight(ot, weight);
        if (ms >= away && a.Get<Mle::Mle>().IsAttached() && b.Get<Mle::Mle>().IsAttached() &&
            peer.Get<Mle::Mle>().IsAttached() && otThreadGetPartitionId(ot) == otThreadGetPartitionId(p) &&
            otThreadGetPartitionId(ot) == otThreadGetPartitionId(live.ot) &&
            otThreadGetLeaderRouterId(ot) == otThreadGetLeaderRouterId(p) &&
            otThreadGetLeaderRouterId(ot) == otThreadGetLeaderRouterId(live.ot) &&
            a.Get<Mle::Mle>().IsLeader() + b.Get<Mle::Mle>().IsLeader() + peer.Get<Mle::Mle>().IsLeader() == 1)
            ++stable;
        else stable = 0;
    }
    if (scan) sim.SetInfraIfImpairmentHook(nullptr);
    for (unsigned id = Echo::kRegular + 1; id <= echo.sent; ++id)
    {
        VerifyOrQuit(!echo.arrived[id] || echo.via[id] == 'A');
        printf("second_reply id=%u peer_ms=%d arrival_ms=%d\n", id,
               echo.peerAt[id] ? int(echo.peerAt[id] - start) : -1, echo.arrived[id] ? int(echo.arrived[id] - start) : -1);
    }
    printf("second_end elected_ms=%u stable_ms=%u denied=%u queued=%u expired=%u cancelled=%u restarts=%u rx=%u\n",
           elected, stable, denied, wire.queued, wire.expired, wire.cancelled, restarts, otLinkGetCounters(live.ot)->mRxTotal);
    VerifyOrQuit(stable >= 30000 && otLinkGetCounters(live.ot)->mRxTotal > rx);
    VerifyOrQuit(!wire.holding && wire.submitted + wire.expired + wire.cancelled == echo.sent);
    TransitState(a, b, peer, leader, live, echo, true);
}
