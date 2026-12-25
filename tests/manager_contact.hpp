// B identifies the other OMR publisher from its own Network Data. No
// neighbor address is written to a log or obtained from the other node.
struct GatewayContact
{
    otNeighborInfo prior{};
    bool pinned = false, continuous = false, foreign = false;
    unsigned origin = 0, advertised = 0;
    uint16_t attempts = 0;

    static bool Usable(otInstance *ot, const otNeighborInfo &info)
    {
        otRouterInfo router{};
        return !info.mIsChild && otThreadGetRouterInfo(ot, info.mRloc16, &router) == OT_ERROR_NONE &&
               router.mLinkEstablished && router.mLinkQualityIn && router.mLinkQualityOut;
    }

    void Pin(Node &b, const Ip6::Prefix &prefix, unsigned ms)
    {
        auto *ot = &b.GetInstance();
        otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
        otBorderRouterConfig entry;
        otError err;
        unsigned count = 0;
        uint16_t owner = 0;
        while ((err = otNetDataGetNextOnMeshPrefix(ot, &it, &entry)) == OT_ERROR_NONE)
        {
            if (!(AsCoreType(&entry.mPrefix) == prefix) || entry.mRloc16 == otThreadGetRloc16(ot)) continue;
            owner = entry.mRloc16;
            ++count;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
        pinned = count == 1 && Published(b, owner, prefix) && Route(b, owner, OT_ROUTE_PREFERENCE_MED) &&
                 otThreadGetNeighborInfoByRloc16(ot, owner, &prior) == OT_ERROR_NONE && Usable(ot, prior);
        continuous = pinned;
        attempts = otThreadGetMleCounters(ot)->mBetterPartitionAttachAttempts;
        printf("contact_pin ms=%u pinned=%d\n", ms, pinned);
    }

    void Poll(otInstance *ot, unsigned ms)
    {
        const auto current = otThreadGetMleCounters(ot)->mBetterPartitionAttachAttempts;
        if (current != attempts)
        {
            printf("contact_attach ms=%u\n", ms);
            attempts = current;
        }
        if (!pinned || ms % 100) return;
        otNeighborInfoIterator it = OT_NEIGHBOR_INFO_ITERATOR_INIT;
        otNeighborInfo info;
        otError err;
        while ((err = otThreadGetNextNeighborInfo(ot, &it, &info)) == OT_ERROR_NONE)
        {
            if (memcmp(&prior.mExtAddress, &info.mExtAddress, sizeof(info.mExtAddress))) continue;
            if (!Usable(ot, info)) break;
            bool same = prior.mRloc16 == info.mRloc16;
            bool monotone = info.mMleFrameCounter >= prior.mMleFrameCounter &&
                            info.mLinkFrameCounter >= prior.mLinkFrameCounter;
            if (!continuous || !same || !monotone)
                printf("contact_base ms=%u moved=%d\n", ms, !same);
            else if (info.mMleFrameCounter > prior.mMleFrameCounter || info.mLinkFrameCounter > prior.mLinkFrameCounter)
            {
                printf("contact_rx ms=%u mle=%d mac=%d\n", ms, info.mMleFrameCounter > prior.mMleFrameCounter,
                       info.mLinkFrameCounter > prior.mLinkFrameCounter);
            }
            prior = info;
            continuous = true;
            return;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND || err == OT_ERROR_NONE);
        if (continuous) printf("contact_lost ms=%u\n", ms);
        continuous = false;
    }
};

#ifdef OPENBR_CONTACT
static Mle::Mle *receiver;
static GatewayContact *observed;
extern "C" void OpenBrLeaderSeen(const void *owner, const otExtAddress *sender, bool leader, bool allocated)
{
    if (owner != receiver || !observed || !observed->pinned || !allocated) return;
    const bool pinned = !memcmp(&observed->prior.mExtAddress, sender, sizeof(*sender));
    if (observed->foreign)
        printf("foreign_router ms=%u pinned=%d leader=%d\n", Now() - observed->origin, pinned, leader);
    if (observed->foreign || (pinned && leader))
    {
        observed->advertised = Now();
        printf("contact_advert ms=%u\n", observed->advertised - observed->origin);
    }
}
#endif
