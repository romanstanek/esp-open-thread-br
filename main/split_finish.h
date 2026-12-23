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
        // Without local matches, let the stock proxy follow a single PTR
        // through SRV, TXT and AAAA, or wait for a delayed first response.
        // Preserve the original query deadline and avoid resubscribing on
        // shutdown, local withdrawal or a change of application handler.
        if (!slot.startedLocal && !slot.overflow && !mQuerySubscribe.IsSet() &&
            mDiscoveryProxy.IsRunning() && !SplitBrowse::local(GetInstance(), response)) {
            unsigned count = 0;
            for (const auto &entry : slot.remote)
                if (entry.ttl) ++count;
            static_assert(kQueryTimeout > SplitBrowse::kWindow, "Browse must leave time for resolution");
            info.mExpireTime += kQueryTimeout - SplitBrowse::kWindow;
            if (count <= 1 && TimerMilli::GetNow() < info.mExpireTime) {
                if (aQuery.Append(info) != kErrorNone) {
                    aResponseCode = Header::kResponseServerFailure;
                    break;
                }
                mProxyQueries.Enqueue(*response.mMessage.Release());
                mTimer.FireAtIfEarlier(info.mExpireTime);
                mDiscoveryProxy.Resolve(aQuery, info); // May respond synchronously.
                return;
            }
        }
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
