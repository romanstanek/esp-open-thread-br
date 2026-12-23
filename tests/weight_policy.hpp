#pragma once
// Included inside ot::Nexus. The fixture supplies a healthy LAN and publishes
// the OMR directly. No RTOS, lwIP or Border Routing Manager is running here.
struct WeightPolicy
{
    otInstance *ot = nullptr;
    lab_partition partition{};
    uint32_t retained[32]{};
    otOperationalDatasetTlvs dataset{};
    otExtendedPanId xpan{};
    uint32_t next = 0, promotion = 0, released = 0, restarted = 0;
    bool qualified = false;
    unsigned attempts = 0;
    uint32_t prefixReady = 0;

    static uint32_t Now() { return Core::Get().GetNowMicro64() / 1000; }

    static void Changed(otChangedFlags flags, void *context)
    {
        auto &worker = *static_cast<WeightPolicy *>(context);
        if (!(flags & (OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID | OT_CHANGED_ACTIVE_DATASET)))
            return;
        otOperationalDatasetTlvs current{};
        SuccessOrQuit(otDatasetGetActiveTlvs(worker.ot, &current));
        VerifyOrQuit(lab_same_dataset(&worker.dataset, &current));
        VerifyOrQuit(!memcmp(otThreadGetExtendedPanId(worker.ot), &worker.xpan, sizeof(worker.xpan)));
        flags &= ~OT_CHANGED_ACTIVE_DATASET;
        const auto role = otThreadGetDeviceRole(worker.ot);
        if (!(flags & OT_CHANGED_THREAD_PARTITION_ID))
        {
            VerifyOrQuit(lab_transition(flags, role, true) == LAB_KEEP);
            return;
        }
        VerifyOrQuit(!worker.promotion && worker.qualified && role == OT_DEVICE_ROLE_LEADER);
        VerifyOrQuit(lab_transition(flags, role, true) == LAB_RESUME);
        worker.promotion = Now();
        VerifyOrQuit(lab_takeover(&worker.partition, otThreadGetPartitionId(worker.ot), worker.promotion));
        lab_neighbor_ready(worker.ot, true, 0, worker.retained, &worker.partition);
        worker.next = worker.promotion; // queued wake, serviced outside the callback
    }

    void Start(Node &gateway)
    {
        ot = &gateway.GetInstance();
        xpan = *otThreadGetExtendedPanId(ot);
        SuccessOrQuit(otDatasetGetActiveTlvs(ot, &dataset));
        SuccessOrQuit(otSetStateChangedCallback(ot, Changed, this));
    }

    void Poll()
    {
        const auto now = Now();
        if (now < next) return;
        const auto role = otThreadGetDeviceRole(ot);
        VerifyOrQuit(lab_role_allowed(role, true) && !strcmp(otThreadGetNetworkName(ot), LAB_NAME));
        bool neighbor = lab_neighbor_ready(ot, false, now, retained, &partition);
        bool ready = lab_partition_ready(&partition, otThreadGetPartitionId(ot), neighbor, now);
        if (qualified) VerifyOrQuit(ready);
        qualified |= ready;
        partition.qualified_router = ready && role == OT_DEVICE_ROLE_ROUTER;
        if (promotion && !partition.election_until_ms && !released)
        {
            VerifyOrQuit(ready && neighbor);
            released = now;
        }
        // The fixture has no Ethernet routing manager. Only gate query
        // eligibility. Wired arrivals and route invalidation are outside this test.
        bool queryAllowed = true;
#ifdef OPENBR_PREFIX_DELAY
        queryAllowed = now - promotion >= OPENBR_PREFIX_DELAY;
#endif
        if (promotion && partition.retry_until_ms && queryAllowed)
        {
            otBorderRouterConfig mesh{};
            otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
            otError status;
            bool observed = false;
            while ((status = otNetDataGetNextOnMeshPrefix(ot, &it, &mesh)) == OT_ERROR_NONE)
            {
                if (!mesh.mOnMesh || !mesh.mStable || !mesh.mPreferred || !mesh.mSlaac ||
                    mesh.mPrefix.mLength != 64 || mesh.mRloc16 != otThreadGetRloc16(ot)) continue;
                Ip6::Prefix expected;
                SuccessOrQuit(expected.FromString("fd01::/64"));
                VerifyOrQuit(!observed && AsCoreType(&mesh.mPrefix) == expected);
                observed = true;
                if (!prefixReady) prefixReady = now;
                unsigned count = lab_retry_queries(ot, &mesh.mPrefix, now, retained, &partition);
                if (count)
                {
                    ++attempts;
                    VerifyOrQuit(count == 1 && released && attempts <= 2);
                    if (!restarted) restarted = now;
                    printf("weighted attempt=%u after_promotion_ms=%u\n", attempts, now - promotion);
                }
            }
            VerifyOrQuit(status == OT_ERROR_NOT_FOUND);
        }
        next = now + (lab_retry_due(&partition, now) ? 100 : 500);
    }

    void Finish(uint32_t start)
    {
        otRemoveStateChangeCallback(ot, Changed, this);
        VerifyOrQuit(promotion && released && partition.restarts == attempts);
        VerifyOrQuit(prefixReady && released - promotion == 1400);
#ifdef OPENBR_PREFIX_DELAY
        VerifyOrQuit(prefixReady - promotion == OPENBR_PREFIX_DELAY);
        VerifyOrQuit(attempts == (OPENBR_PREFIX_DELAY < LAB_ELECTION_MS ? 1u : 0u));
#elif defined(OPENBR_WEIGHT_WIRE)
        VerifyOrQuit(!attempts && prefixReady <= released);
#elif defined(OPENBR_WEIGHT_RECOVERY)
        VerifyOrQuit(attempts == 1 && restarted == released);
#else
        VerifyOrQuit(!attempts && prefixReady > promotion + LAB_ELECTION_MS);
#endif
        printf("weighted prefix_ms=%u\n", prefixReady - start);
        printf("weighted policy promotion_ms=%u neighbor_ms=%u restart_ms=%u attempts=%u\n",
               promotion - start, released - start, restarted ? restarted - start : 0, partition.restarts);
    }
};
