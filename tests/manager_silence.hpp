// Simulation only. Observe the withdrawn gateway from the time it stops
// publishing. The observer has no access to radio geometry or other nodes.
struct QuietLeader
{
    GatewayContact contact;
    unsigned threshold = 120000;
    bool intervene = false, proof = false;
    unsigned pending = 0;

    static void Reattach(Gateway &gateway)
    {
        gateway.CheckIdentity();
        SuccessOrQuit(otThreadSetEnabled(gateway.ot, false));
        gateway.CheckIdentity();
        SuccessOrQuit(otThreadSetEnabled(gateway.ot, true));
        VerifyOrQuit(otThreadGetDeviceRole(gateway.ot) == OT_DEVICE_ROLE_DETACHED);
    }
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
        if (contact.pinned) contact.Poll(gateway.ot, now);
        if ((used && !pending) || now % 100) return;
        auto *ot = gateway.ot;
        const uint32_t count = otLinkGetCounters(ot)->mRxData;
        const uint32_t id = otThreadGetPartitionId(ot);
        bool eligible = otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_LEADER &&
                        otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED && !HasChild(ot);
        if (pending)
        {
            CheckProof(gateway, now, eligible && partition == id);
            return;
        }
        if (!eligible)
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
            if (intervene) Reattach(gateway);
            if (proof)
            {
                pending = now;
                CheckProof(gateway, now, true);
            }
        }
        last = now;
        data = count;
    }

    void CheckProof(Gateway &gateway, unsigned now, bool eligible)
    {
#ifdef OPENBR_CONTACT
        eligible = eligible && !receiver->IsAttaching();
#endif
        const unsigned age = Now() - contact.advertised;
        const bool fresh = contact.advertised && age < 100;
        if (eligible && !fresh && now - pending < 500) return;
        printf("contact_decision ms=%u eligible=%d age=%d cycle=%d\n", now, eligible,
               fresh ? int(age) : -1, eligible && fresh);
        pending = 0;
        if (eligible && fresh) Reattach(gateway);
    }
};
