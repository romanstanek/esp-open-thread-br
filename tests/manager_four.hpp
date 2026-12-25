// A fourth Thread device, independent of the LAN host and both gateways.
// Joining copies the active dataset and starts attachment asynchronously.
struct FourthRouter
{
    Node *node = nullptr;
    uint16_t locator = Mle::kInvalidRloc16;
    bool requested = false, reachable = false;

    void Join(Core &sim, Node &a, unsigned ms)
    {
        VerifyOrQuit(!node);
        node = &sim.CreateNode();
        node->Join(a);
        printf("four_join ms=%u\n", ms);
    }

    void Poll(Node &a, unsigned ms)
    {
        if (!node || reachable) return;
        auto &mle = node->Get<Mle::Mle>();
        if (!requested && mle.IsChild())
        {
            SuccessOrQuit(otThreadBecomeRouter(&node->GetInstance()));
            requested = true;
        }
        if (!mle.IsRouter()) return;
        if (locator == Mle::kInvalidRloc16)
        {
            locator = mle.GetRloc16();
            printf("four_router ms=%u loc=%u\n", ms, locator);
        }
        if (a.Get<RouterTable>().GetNextHop(locator) != Mle::kInvalidRloc16)
        {
            reachable = true;
            printf("four_hop ms=%u loc=%u\n", ms, locator);
        }
    }

    void Finish(Node &a, const otOperationalDatasetTlvs &original)
    {
        VerifyOrQuit(node && reachable && node->Get<Mle::Mle>().IsRouter());
        auto *ot = &node->GetInstance();
        otOperationalDatasetTlvs dataset{};
        SuccessOrQuit(otDatasetGetActiveTlvs(ot, &dataset));
        VerifyOrQuit(lab_same_dataset(&dataset, &original) && otThreadGetRloc16(ot) == locator &&
                     otThreadGetPartitionId(ot) == otThreadGetPartitionId(&a.GetInstance()) &&
                     otThreadGetLeaderRouterId(ot) == otThreadGetLeaderRouterId(&a.GetInstance()) &&
                     a.Get<RouterTable>().GetNextHop(locator) != Mle::kInvalidRloc16);
        printf("four_end loc=%u partition=1 dataset=1\n", locator);
    }
};
