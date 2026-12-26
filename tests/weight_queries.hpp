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

