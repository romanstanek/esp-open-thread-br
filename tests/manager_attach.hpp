#pragma once
#include <openthread/thread.h>
#include "thread/mle.hpp"

// Sample the peer after each 1 ms Nexus step. These are first observed
// states, not frame timestamps. A state shorter than a step can be missed.
struct ManagerAttach
{
    explicit ManagerAttach(Node &peer)
        : mle(peer.Get<Mle::Mle>())
        , counters(*otThreadGetMleCounters(&peer.GetInstance()))
        , initial(counters)
    {
    }

    void Poll()
    {
        const unsigned now = Now();
        if (!leader && mle.IsLeader()) leader = now;
        if (!child && mle.IsChild()) child = now;

        // A qualifying advertisement starts a better-partition attempt.
        // Exclude candidates from any earlier, unrelated attachment.
        if (!better && counters.mBetterPartitionAttachAttempts != initial.mBetterPartitionAttachAttempts)
            better = now;
        if (!better || !mle.IsAttaching()) return;
        const auto &parent = mle.GetParentCandidate();
        if (!candidate && !parent.IsStateInvalid()) candidate = now;
        // SendChildIdRequest marks the candidate valid before sending.
        if (!childRequest && parent.IsStateValid()) childRequest = now;
    }

    void Report(unsigned cut) const
    {
        auto elapsed = [cut](unsigned time) { return time ? time - cut : 0u; };
        auto delta = [](uint16_t end, uint16_t start) -> unsigned { return static_cast<uint16_t>(end - start); };
        printf("attach leader_ms=%u better_ms=%u candidate_ms=%u child_request_ms=%u child_ms=%u "
               "better_attempts=%u detached_attempts=%u partition_changes=%u\n",
               elapsed(leader), elapsed(better), elapsed(candidate), elapsed(childRequest), elapsed(child),
               delta(counters.mBetterPartitionAttachAttempts, initial.mBetterPartitionAttachAttempts),
               delta(counters.mAttachAttempts, initial.mAttachAttempts),
               delta(counters.mPartitionIdChanges, initial.mPartitionIdChanges));
    }

private:
    Mle::Mle &mle;
    // The pinned API returns the instance's live counters. Keep a separate
    // snapshot at cut so boot and formation activity are excluded.
    const otMleCounters &counters;
    const otMleCounters initial;
    unsigned leader = 0, better = 0, candidate = 0, childRequest = 0, child = 0;
};
