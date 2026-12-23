// Server::ResolveByProxy, after an SRP miss with no application handler.
// A direct SRV question (alone or with TXT) can wait
// for AAAA just like the single-instance continuation of a PTR browse.
if (info.mQuestions.IsFor(kRrTypeSrv)) {
    for (auto &slot : directLookups) {
        if (slot.query) continue;
        slot.query = query;
        slot.phase = SplitLookup::kCacheWalk;
        slot.ifIndex = Get<BorderRouter::InfraIf>().GetIfIndex();
        slot.questionBytes = static_cast<uint16_t>(query->GetLength() - sizeof(info));
        mDiscoveryProxy.Resolve(*query, info);
        if (slot.query) slot.phase = SplitLookup::kWaiting;
        return;
    }
    // Never fall back to an unchecked response under load.
    Finalize(*query, Header::kResponseServerFailure);
    return;
}
