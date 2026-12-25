// Simulation only. Observe the withdrawn gateway from the time it stops
// publishing. The observer has no access to radio geometry or other nodes.
struct QuietLeader
{
    unsigned threshold = 120000;
    bool intervene = false;
    bool tracking = false, used = false;
    unsigned last = 0;
    uint32_t data = 0, partition = 0;

    static bool HasChild(otInstance *ot)
    {
        otNeighborInfoIterator it = OT_NEIGHBOR_INFO_ITERATOR_INIT;
        otNeighborInfo info;
        otError err;
        while ((err = otThreadGetNextNeighborInfo(ot, &it, &info)) == OT_ERROR_NONE)
            if (info.mIsChild) return true;
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
        return false;
    }

    void Poll(Gateway &gateway, unsigned now)
    {
        if (used || now % 100) return;
        auto *ot = gateway.ot;
        const uint32_t count = otLinkGetCounters(ot)->mRxData;
        const uint32_t id = otThreadGetPartitionId(ot);
        if (otThreadGetDeviceRole(ot) != OT_DEVICE_ROLE_LEADER ||
            otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED || HasChild(ot))
        {
            if (tracking) printf("quiet_reset ms=%u\n", now);
            tracking = false;
            return;
        }
        if (!tracking || partition != id || count < data)
        {
            tracking = true;
            partition = id;
            last = now;
            data = count;
            printf("quiet_start ms=%u data=%u\n", now, data);
            return;
        }
        if (count == data) return;
        printf("quiet_rx ms=%u data=%u\n", now, count);
        if (now - last >= threshold)
        {
            used = true;
            printf("quiet_trigger ms=%u gap=%u cycle=%d\n", now, now-last, intervene);
            if (intervene)
            {
                gateway.CheckIdentity();
                SuccessOrQuit(otThreadSetEnabled(ot, false));
                gateway.CheckIdentity();
                SuccessOrQuit(otThreadSetEnabled(ot, true));
                VerifyOrQuit(otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_DETACHED);
            }
        }
        last = now;
        data = count;
    }
};
