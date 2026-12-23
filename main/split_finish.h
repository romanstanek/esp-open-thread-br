// Server::Finalize, after detaching the pending message from its queue.
for (auto &slot : collectors) {
    if (slot.query != &aQuery) continue;
    slot.close();
    if (aResponseCode != Header::kResponseSuccess) break;
    response.mSection = kAnswerSection;
    const auto &infra = Get<BorderRouter::InfraIf>();
    if (info.mExpireTime <= TimerMilli::GetNow() && otMdnsIsEnabled(&GetInstance()) &&
        infra.IsRunning() && infra.GetIfIndex() == slot.browser.mInfraIfIndex) {
        if (slot.overflow) aResponseCode = Header::kResponseServerFailure;
        for (const auto &entry : slot.remote) {
            if (!entry.ttl || SplitBrowse::local(GetInstance(), response, entry.label)) continue;
            if (response.AppendPtrRecord(entry.label, DiscoveryProxy::CapTtl(entry.ttl)) != kErrorNone) {
                aResponseCode = Header::kResponseServerFailure;
                break;
            }
        }
    }
    // Re-read current SRP records. Upstream appends the optional
    // additional section only for a single answer across both sources.
    Error status = response.ResolveBySrp();
    if (status == kErrorNone) ++mCounters.mResolvedBySrp;
    else if (status != kErrorNotFound) aResponseCode = Header::kResponseServerFailure;
    break;
}
