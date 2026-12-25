// Shared only by disposable interval translation units. Select
// one request on B by instance and sequence. No production hooks.
#pragma once
#include <openthread/ip6.h>

struct IntervalReply
{
    otInstance *receiver = nullptr;
    uint16_t sequence = 0;
    char outcome = 0;
    unsigned fault = 0;
    bool allocating = false;
    unsigned entered = 0, allocations = 0, failures = 0, submitted = 0, accepted = 0;
    unsigned denied = 0;

    bool Match(otInstance *instance, uint16_t seq) const
    {
        return instance == receiver && seq == sequence;
    }

    bool Deny(otInstance *instance)
    {
        if (fault != 6 || !allocating || receiver != instance) return false;
        ++denied;
        return true;
    }
};

inline IntervalReply intervalReply;
