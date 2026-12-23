#pragma once
// Included inside ot::Nexus by return_path.cpp.

// A restarted address query can release multiple queued probes between
// samples. Keep the first timestamp for each ID even if echoes arrive late.
struct WeightedReplies
{
    uint32_t start = 0;
    uint32_t at[201]{};
    uint16_t first = 0, last = 0;
    unsigned count = 0, duplicates = 0;

    static void Receive(void *context, otMessage *, const otMessageInfo *, const otIcmp6Header *header)
    {
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
        auto &log = *static_cast<WeightedReplies *>(context);
        const auto id = icmp.GetId();
        const uint32_t elapsed = Core::Get().GetNow().GetValue() - log.start;
        VerifyOrQuit(id > 0 && id <= 200 && elapsed);
        log.last = id;
        if (log.at[id])
        {
            ++log.duplicates;
            return;
        }
        if (!log.count) log.first = id;
        log.at[id] = elapsed;
        ++log.count;
    }
};

#ifdef OPENBR_WEIGHT_RESTART
extern "C" void lab_restart_queries(otInstance *instance);

static void RestartWeightedQuery(Node &live, const Ip6::Address &dst)
{
    auto *instance = &live.GetInstance();
    VerifyOrQuit(otThreadGetDeviceRole(instance) == OT_DEVICE_ROLE_LEADER);
    // RestartAddressQueries affects both pending lists. Require exactly
    // one restartable entry and match its entire EID, beyond the OMR /64.
    auto pending = [&]() {
        otCacheEntryIterator it{};
        otCacheEntryInfo entry{}, target{};
        otError status;
        while ((status = otThreadGetNextCacheEntry(instance, &entry, &it)) == OT_ERROR_NONE)
        {
            if (entry.mState == OT_CACHE_ENTRY_STATE_CACHED || entry.mState == OT_CACHE_ENTRY_STATE_SNOOPED)
                continue;
            VerifyOrQuit(entry.mState == OT_CACHE_ENTRY_STATE_QUERY || entry.mState == OT_CACHE_ENTRY_STATE_RETRY_QUERY);
            VerifyOrQuit(!target.mTimeout && entry.mTimeout && !entry.mRampDown && AsCoreType(&entry.mTarget) == dst);
            target = entry;
        }
        VerifyOrQuit(status == OT_ERROR_NOT_FOUND && target.mTimeout);
        return target;
    };
    const auto before = pending();
    lab_restart_queries(instance);
    const auto after = pending();
    VerifyOrQuit(after.mState == OT_CACHE_ENTRY_STATE_QUERY && !after.mCanEvict &&
                 after.mTimeout == OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_TIMEOUT);
    printf("weighted query_restart state=%u timeout_s=%u restarted_timeout_s=%u\n",
           static_cast<unsigned>(before.mState), before.mTimeout, after.mTimeout);
}
#endif
